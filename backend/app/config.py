"""App settings, read from environment variables (or a local .env file).

Secrets never live in the repo. See .env.example for the names.
"""

from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "postgresql://postgres:postgres@localhost:5432/ntsb_rag"
    log_level: str = "INFO"

    # Embeddings (D-020). The key is a SecretStr: it prints as '**********'.
    gemini_api_key: SecretStr | None = None
    embedding_max_requests_per_run: int = 50


@lru_cache
def get_settings() -> Settings:
    return Settings()
