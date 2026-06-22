"""
Core configuration and settings
"""
import os
from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    """Application settings"""
    
    # App Info
    app_name: str = "SynthLayer Semantic Layer API"
    app_version: str = "2.0.0"
    app_description: str = "OSI-compliant semantic layer with hybrid SQLite + GitHub storage"
    
    # Database
    database_url: str = "sqlite:///./synthlayer.db"
    
    # API
    api_prefix: str = "/api"
    
    # CORS
    cors_origins: list = ["*"]

    # LLM (OpenAI) — used for JSON/VARIANT column synthesis
    openai_api_key: str | None = None
    openai_model: str = "gpt-4o-mini"
    openai_max_concurrent: int = 5
    llm_batch_size: int = 50
    llm_include_few_shot: bool = True

    # Disk-backed job artifacts (profile engine). None → tempdir.
    artifact_dir: str | None = None
    
    model_config = SettingsConfigDict(
        env_file=".env",
        case_sensitive=False,
    )

settings = Settings()
