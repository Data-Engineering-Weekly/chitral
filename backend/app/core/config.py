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
    
    model_config = SettingsConfigDict(
        env_file=".env",
        case_sensitive=False,
    )

settings = Settings()
