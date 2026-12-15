"""Build the real answer model from settings: Gemini behind the disk cache (D-029)."""

from __future__ import annotations

from app.config import Settings
from app.embedding.budget import DailyBudget
from app.generation.cache import AnswerCache, CachedAnswerModel
from app.generation.gemini import MAX_ATTEMPTS, GeminiAnswerModel, answer_budget
from app.generation.model import MAX_OUTPUT_TOKENS, REQUEST_TIMEOUT_S, ModelError
from app.generation.output import SCHEMA_VERSION
from app.retrieval.rerank import RERANK_MAX_OUTPUT_TOKENS, RERANK_SCHEMA_VERSION, RERANK_TIMEOUT_S

# D-032: in the product a failed rerank falls back at once (no retries), so a failure
# costs the user at most one 10 s timeout before the vector top 10 is used.
PRODUCT_RERANK_ATTEMPTS = 1


def gemini_answer_model(
    settings: Settings,
    cache: AnswerCache,
    *,
    max_requests: int | None = None,
    budget: DailyBudget | None = None,
    max_output_tokens: int = MAX_OUTPUT_TOKENS,
    timeout: float = REQUEST_TIMEOUT_S,
    schema_version: str = SCHEMA_VERSION,
    max_attempts: int = MAX_ATTEMPTS,
) -> tuple[CachedAnswerModel, GeminiAnswerModel]:
    """Returns (the cached model to use, the raw client for its counters). The defaults
    are the answer model's; the reranker passes its own output limit, timeout and
    schema version (D-030b c2)."""
    key = settings.gemini_api_key
    if key is None or not key.get_secret_value().strip():
        raise ModelError("GEMINI_API_KEY is not set (put it in backend/.env).")
    if not settings.answer_model:
        raise ModelError("ANSWER_MODEL is not set (put the probed model id in backend/.env).")
    raw = GeminiAnswerModel(
        key,
        model=settings.answer_model,
        budget=budget
        or answer_budget(settings.answer_ledger_path, settings.answer_daily_request_budget),
        max_requests_per_run=(
            settings.answer_max_requests_per_run if max_requests is None else max_requests
        ),
        schema_field=settings.answer_schema_field,
        max_output_tokens=max_output_tokens,
        timeout=timeout,
        max_attempts=max_attempts,
    )
    return CachedAnswerModel(raw, cache, raw.settings_key(), schema_version), raw


def gemini_rerank_model(
    settings: Settings,
    cache: AnswerCache,
    *,
    max_requests: int | None = None,
    budget: DailyBudget | None = None,
    max_attempts: int = PRODUCT_RERANK_ATTEMPTS,
) -> tuple[CachedAnswerModel, GeminiAnswerModel]:
    """The answer model with the rerank settings (D-030b c2): 256 output tokens, a 10 s
    timeout, schema rerank-v1. Attempts are not part of the cache key, so the product
    (1 attempt) and the evaluation (3) read and write the same cached replies."""
    return gemini_answer_model(
        settings,
        cache,
        max_requests=max_requests,
        budget=budget,
        max_output_tokens=RERANK_MAX_OUTPUT_TOKENS,
        timeout=RERANK_TIMEOUT_S,
        schema_version=RERANK_SCHEMA_VERSION,
        max_attempts=max_attempts,
    )
