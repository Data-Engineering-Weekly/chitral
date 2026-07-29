"""
Core configuration and settings
"""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings"""

    # App Info
    app_name: str = "SynthLayer Semantic Layer API"
    app_version: str = "2.0.0"
    app_description: str = "OSI-compliant semantic layer with hybrid SQLite + GitHub storage"

    # Database
    database_url: str = "sqlite:///./synthlayer.db"

    # Optional MongoDB URI for local/dev connector use (from .env MONGODB_URL).
    # Connector requests still pass credentials explicitly; this field only
    # prevents Settings from rejecting the env var as an unknown key.
    mongodb_url: str | None = None

    # API
    api_prefix: str = "/api"

    # CORS — localhost frontends only by default (local single-user tool).
    # Override via env, e.g. CORS_ORIGINS=["http://localhost:5173","https://app.example"]
    # Do not use ["*"] on a networked deployment without authentication.
    cors_origins: list[str] = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:5174",
        "http://127.0.0.1:5174",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ]

    # LLM (OpenAI) — used for JSON/VARIANT column synthesis
    openai_api_key: str | None = None
    openai_model: str = "gpt-4o-mini"
    openai_max_concurrent: int = 5
    llm_batch_size: int = 50
    llm_include_few_shot: bool = True

    # Disk-backed job artifacts (profile engine). None → tempdir.
    artifact_dir: str | None = None

    # Fernet key (url-safe base64) for encrypting saved data-source credentials.
    # If unset, a key is loaded from / written to datasource_key_file.
    datasource_encryption_key: str | None = None
    datasource_key_file: str | None = None  # default: backend/.datasource_key

    model_config = SettingsConfigDict(
        env_file=".env",
        case_sensitive=False,
        extra="ignore",
    )


settings = Settings()
