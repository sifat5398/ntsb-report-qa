"""App settings, read from environment variables (or a local .env file).

Secrets never live in the repo. See .env.example for the names.
"""

import re
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

DEFAULT_LEDGER_PATH = Path(__file__).resolve().parents[2] / "data" / "cache" / "usage.sqlite"
DEFAULT_ANSWER_LEDGER_PATH = DEFAULT_LEDGER_PATH.with_name("answer_usage.sqlite")
DEFAULT_JUDGE_LEDGER_PATH = DEFAULT_LEDGER_PATH.with_name("judge_usage.sqlite")
# https anywhere, http only on this computer. No wildcard, path or trailing slash.
ORIGIN = re.compile(r"https://[a-z0-9.-]+(:\d+)?|http://(localhost|127\.0\.0\.1)(:\d+)?")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "postgresql://postgres:postgres@localhost:5432/ntsb_rag"
    log_level: str = "INFO"

    # Embeddings (D-020). The key is a SecretStr: it prints as '**********'.
    gemini_api_key: SecretStr | None = None
    embedding_max_requests_per_run: int = 50
    # Texts sent per quota day, kept across runs (D-025). Tests point this at a temp file.
    embedding_ledger_path: Path = DEFAULT_LEDGER_PATH
    # What the embedder sees: "ANC21LA073 | Section\n\n<chunk text>" or the chunk text only.
    # The stored chunk text is identical either way. Compared in Phase 6 (D-020).
    embed_input: Literal["with_context", "text_only"] = "with_context"

    # Answer model (D-029). The model id is set after the probe; no default on purpose.
    answer_model: str | None = None
    answer_schema_field: Literal["responseJsonSchema", "responseSchema"] = "responseJsonSchema"
    answer_max_requests_per_run: int = 20
    # Requests per quota day, kept across runs (450 of Google's 500). Tests use a temp file.
    answer_ledger_path: Path = DEFAULT_ANSWER_LEDGER_PATH
    answer_daily_request_budget: int = 450
    # Layer (a), D-029: OFF (None) until Phase 6 calibrates it on the dev split.
    refusal_min_similarity: float | None = None

    # Judge model (D-030): a different provider from the answer model.
    groq_api_key: SecretStr | None = None
    judge_model: str = "openai/gpt-oss-120b"
    # Tokens per UTC day, kept across runs: a hard stop at 150K of Groq's 200K (D-030).
    judge_ledger_path: Path = DEFAULT_JUDGE_LEDGER_PATH
    judge_daily_token_budget: int = 150_000

    # Limits on POST /v1/ask (D-034, D-036; the owner's values, pinned by a test). "Per day"
    # is the UTC day. The counters are in memory: a restart resets them. The page "How it
    # works" shows these defaults: after a change, run `make page-data`.
    ask_max_body_bytes: int = Field(default=16_384, ge=1)
    ask_per_minute_per_ip: int = Field(default=5, ge=1)
    ask_per_day_per_ip: int = Field(default=30, ge=1)
    ask_per_day_total: int = Field(default=50, ge=1)
    ask_max_document_ids: int = Field(default=20, ge=1)
    rate_limit_max_addresses: int = Field(default=1_000, ge=1)
    # Only when the app is reachable ONLY through one proxy that appends the client's
    # address to X-Forwarded-For (Phase 10). Otherwise clients could fake their address.
    trusted_proxy: bool = False
    # Only behind Cloudflare, like on Render: take the address from CF-Connecting-IP
    # (app/api/visitor.py, D-036). Anywhere else a client can send that header itself.
    cloudflare_client_ip: bool = False

    # Web pages that may read the API from a browser (D-035), separated by commas.
    cors_allowed_origins: Annotated[tuple[str, ...], NoDecode] = ("http://localhost:3000",)

    # Limits on one file (D-034; the owner's values, pinned by a test).
    upload_max_bytes: int = Field(default=10_000_000, ge=1)
    upload_max_pages: int = Field(default=25, ge=1)
    upload_max_chars: int = Field(default=60_000, ge=1)  # after cleaning
    upload_max_embedding_texts: int = Field(default=90, ge=1)
    # The file is parsed in its own process, which is killed at this time or memory.
    upload_parse_timeout_s: float = Field(default=20.0, gt=0)
    upload_parse_memory_mb: int = Field(default=512, ge=128)

    @field_validator("cors_allowed_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return tuple(part.strip() for part in value.split(",") if part.strip())
        return value

    @field_validator("cors_allowed_origins")
    @classmethod
    def _check_origins(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for origin in value:
            if not ORIGIN.fullmatch(origin):
                raise ValueError(f"not an allowed origin (like https://example.com): {origin!r}")
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()
