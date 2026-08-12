"""
Core configuration and settings
"""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings"""

    # App Info
    app_name: str = "Chitral Semantic Layer API"
    app_version: str = "2.0.0"
    app_description: str = "OSI-compliant semantic layer with hybrid SQLite + GitHub storage"

    # Database
    database_url: str = "sqlite:///./chitral.db"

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

    # Temporal/journey program capabilities. These are server-controlled and
    # remain inaccessible until their phase gates have passed.
    generation_specs_enabled: bool = False
    temporal_generation_enabled: bool = False
    journey_generation_enabled: bool = False
    generation_preview_enabled: bool = False
    lakehouse_publication_enabled: bool = False

    # Generation specification admission limits. Product defaults are
    # conservative and may be configured downward for smaller deployments.
    generation_spec_max_payload_bytes: int = 1_048_576
    generation_spec_max_string_length: int = 4096
    generation_spec_max_datasets: int = 50
    generation_spec_max_relationships: int = 200
    generation_spec_max_event_definitions: int = 100
    generation_spec_max_temporal_constraints: int = 200
    generation_spec_max_transitions: int = 200
    generation_spec_max_outputs: int = 20
    generation_spec_max_graph_nodes: int = 150
    generation_spec_max_graph_edges: int = 600
    generation_spec_max_duration_ms: int = 315_360_000_000
    generation_spec_max_occurrences: int = 10_000
    temporal_anchor_memory_limit_bytes: int = 268_435_456
    temporal_batch_size: int = 100_000
    journey_maximum_expansion_rows: int = 1_000_000_000
    journey_batch_maximum_rows: int = 1_000_000
    preview_default_rows_per_table: int = 100
    preview_maximum_rows_per_table: int = 500
    preview_maximum_bytes: int = 10 * 1024 * 1024
    preview_deadline_seconds: float = 30.0
    preview_maximum_histogram_bins: int = 20
    preview_maximum_diagnostics: int = 100
    quality_signing_key: str = "chitral-local-quality-signing-key-v1"
    output_target_part_bytes: int = 268_435_456
    output_maximum_parts_per_table: int = 1_024
    # Phase-8 execution controls. These defaults preserve a conservative,
    # single-node isolated deployment; adopters may configure lower limits.
    generation_execution_max_tables: int = 50
    generation_execution_max_rows: int = 100_000_000
    generation_execution_max_estimated_bytes: int = 50 * 1024 * 1024 * 1024
    generation_execution_max_active_jobs: int = 8
    generation_execution_deadline_seconds: float = 3600.0
    generation_worker_lease_seconds: float = 120.0
    generation_destination_allowlist_enforced: bool = False
    generation_allowed_sink_ids: list[str] = []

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
